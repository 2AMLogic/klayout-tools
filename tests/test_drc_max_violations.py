"""Curated-engine ``--max-violations`` (issue #8215).

``klt drc --engine curated`` used to reject ``--max-violations`` ("the
curated report is bounded by its rule set"), which a per-vertex
``*.ongrid.1`` rule on a large via array disproves: 1,418,845 markers made a
673 MB JSON envelope whose verdict-bearing fields were a few KB, so a failing
dense run could not be recorded as checkable evidence. The klayout engine's
#4464 contract now holds on both engines: cap what is *serialized*, never
what is *counted*.

Kept out of ``tests/test_drc.py``: that file sits at its per-file size
ceiling, so the #8215 coverage lands here instead (the helpers it needs are
imported from ``test_drc``, the same cross-module pattern
``test_drc_top_replay.py`` uses).
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.drc import check_drc_report, drc_exit_code, run_drc
from klayout_tools.drc_violation_cap import cap_report_violations
from test_drc import (
    _WAIVED_CELL,
    _drc_response_validator,
    _hier_gds,
    _make_clean_layout,
    _make_violation_layout,
    _waiver,
    _waivers_file,
    _write_report,
)


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Shadows pytest's ``tmp_path`` for this module, seeding a ``.git``
    marker so the layouts resolve repo-scoped and ``--check`` can locate
    them -- the same override ``tests/test_drc.py`` applies (issue #2659;
    see its fixture for the full rationale)."""

    (tmp_path / ".git").mkdir()
    return tmp_path


_CAP_FIELDS = ("violations", "violations_truncated", "violations_serialized")


def _make_mixed_source_cells_layout() -> kdb.Layout:
    """Two violating leaf cells under ``TOP``: ``sky130_fd_sc_hd__inv_2``
    placed twice and ``sky130_fd_sc_hd__nand2_1`` once, each carrying one
    seeded ``poly.width.1`` violation -- so a cell-scoped waiver splits the
    three findings into two waived and one kept."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    poly = layout.layer(66, 20)
    layout.set_info(poly, kdb.LayerInfo(66, 20, "poly.drawing"))

    inv = layout.create_cell("sky130_fd_sc_hd__inv_2")
    inv.shapes(poly).insert(kdb.Box(0, 0, 50, 2000))  # 50 dbu < 150 -> violation
    nand = layout.create_cell("sky130_fd_sc_hd__nand2_1")
    nand.shapes(poly).insert(kdb.Box(0, 0, 50, 2000))

    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(kdb.Vector(0, 0))))
    top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(kdb.Vector(5000, 0))))
    top.insert(kdb.CellInstArray(nand.cell_index(), kdb.Trans(kdb.Vector(10000, 0))))
    return layout


# ---------------------------------------------------------------------------
# library: run_drc(max_violations=...)
# ---------------------------------------------------------------------------


def test_run_drc_max_violations_caps_serialized_list(tmp_path):
    """The cap trims ``violations[]`` only -- to the first N in the report's
    sort order -- while totals, metrics and status stay true."""
    gds = _hier_gds(tmp_path)

    full = run_drc(gds, "sky130")
    capped = run_drc(gds, "sky130", max_violations=1)

    assert capped["violations"] == full["violations"][:1]
    assert [v["bbox"]["left"] for v in capped["violations"]] == [0]
    assert capped["violation_count"] == 3
    assert capped["rule_counts"] == {"poly.width.1": 3}
    assert capped["metrics"] == {"drc__error__count": 3}
    assert capped["status"] == "violations"
    assert drc_exit_code(capped) == 3
    assert capped["violations_truncated"] is True
    assert capped["violations_serialized"] == 1
    assert "violations_truncated" not in full
    assert "violations_serialized" not in full
    # Everything but `violations` and the two cap flags is the uncapped run's
    # (`coverage`, `source_cell_rollup`, `provenance`, ...).
    assert {k: v for k, v in capped.items() if k not in _CAP_FIELDS} == {
        k: v for k, v in full.items() if k not in _CAP_FIELDS
    }


def test_run_drc_max_violations_keeps_curated_key_order(tmp_path):
    """The curated order -- ``violations`` before ``coverage`` -- is kept,
    with the two cap flags emitted directly ahead of ``violations`` like the
    klayout engine's, and nothing inserted when the cap does not bite."""
    gds = _hier_gds(tmp_path)

    capped = list(run_drc(gds, "sky130", max_violations=1))
    uncapped = list(run_drc(gds, "sky130"))

    assert capped.index("violations_truncated") == capped.index("metrics") + 1
    assert capped.index("violations_serialized") == capped.index("metrics") + 2
    assert capped.index("violations") == capped.index("metrics") + 3
    assert capped.index("violations") < capped.index("coverage")
    assert uncapped.index("violations") == uncapped.index("metrics") + 1
    assert uncapped.index("violations") < uncapped.index("coverage")


def test_run_drc_max_violations_zero_is_summary_only(tmp_path):
    gds = _hier_gds(tmp_path)

    report = run_drc(gds, "sky130", max_violations=0)

    assert report["violations"] == []
    assert report["violations_truncated"] is True
    assert report["violations_serialized"] == 0
    assert report["violation_count"] == 3
    assert report["rule_counts"] == {"poly.width.1": 3}
    assert report["status"] == "violations"
    assert "coverage" in report
    # The roll-up consumed the full list before anything was dropped.
    assert report["source_cell_rollup"] == [
        {
            "source_cell": _WAIVED_CELL,
            "rule": "poly.width.1",
            "count": 3,
            "waived_count": 0,
        }
    ]


@pytest.mark.parametrize("max_violations", [3, 10])
def test_run_drc_max_violations_not_exceeded_is_byte_identical(
    tmp_path, max_violations
):
    """``N >= count`` truncates nothing: no cap fields, and the report is
    byte-identical (key order included) to an uncapped run's."""
    gds = _hier_gds(tmp_path)

    full = run_drc(gds, "sky130")
    report = run_drc(gds, "sky130", max_violations=max_violations)

    assert "violations_truncated" not in report
    assert "violations_serialized" not in report
    assert json.dumps(report) == json.dumps(full)


def test_run_drc_max_violations_applies_after_waivers(tmp_path):
    """The cap applies to the post-waiver ``violations`` list: waivers leave
    the counts first (so ``N >= kept`` truncates nothing), ``waived[]`` is
    never capped, and ``source_cell_rollup``/``waived_*`` are the uncapped
    run's."""
    path = tmp_path / "mixed.gds"
    _make_mixed_source_cells_layout().write(str(path))
    waivers = _waivers_file(tmp_path, [_waiver()])

    full = run_drc(str(path), "sky130", waivers_file=waivers)
    assert full["violation_count"] == 1
    assert full["waived_count"] == 2

    # Three findings, two waived -> one kept; a cap of 1 bites nothing.
    at_count = run_drc(str(path), "sky130", waivers_file=waivers, max_violations=1)
    assert "violations_truncated" not in at_count
    assert json.dumps(at_count) == json.dumps(full)

    # Summary-only: the kept marker is counted but not serialized, while the
    # waived markers are still reported in full.
    summary = run_drc(str(path), "sky130", waivers_file=waivers, max_violations=0)
    assert summary["violations"] == []
    assert summary["violations_truncated"] is True
    assert summary["violations_serialized"] == 0
    assert summary["violation_count"] == 1
    assert summary["rule_counts"] == {"poly.width.1": 1}
    assert summary["status"] == "violations"
    assert summary["waived_count"] == 2
    assert summary["waived"] == full["waived"]
    assert summary["waived_rule_counts"] == full["waived_rule_counts"]
    assert summary["source_cell_rollup"] == full["source_cell_rollup"]


def test_run_drc_max_violations_zero_kept_is_not_truncation(tmp_path):
    """A waiver run that waives every marker leaves nothing to cap: zero kept
    against ``--max-violations 0`` is not "more than N", so no cap fields."""
    gds = _hier_gds(tmp_path)
    waivers = _waivers_file(tmp_path, [_waiver()])

    report = run_drc(gds, "sky130", waivers_file=waivers, max_violations=0)

    assert report["status"] == "clean"
    assert report["violations"] == []
    assert "violations_truncated" not in report
    assert "violations_serialized" not in report
    assert report["waived_count"] == 3


def test_curated_max_violations_leaves_negative_control_uncapped(tmp_path):
    """The control run is graded on its full violation list: a summary-only
    cap on the primary report must neither empty the control's ``violations``
    (failing the category check) nor alter its ``negative_control`` block."""
    bad = tmp_path / "bad.gds"
    _make_violation_layout().write(str(bad))
    good = _hier_gds(tmp_path)

    report = run_drc(
        good,
        "sky130",
        negative_control=str(bad),
        negative_control_categories=["poly.width.1"],
        max_violations=0,
    )

    assert report["violations"] == []
    assert report["violation_count"] == 3
    assert report["negative_control"] == {
        "file": str(bad),
        "status": "passed",
        "violation_count": 1,
        "rules_found": ["poly.width.1"],
        "expected_categories": ["poly.width.1"],
    }


# ---------------------------------------------------------------------------
# the pure step over the finished report
# ---------------------------------------------------------------------------


def _finished_report(violations, **extra):
    return {
        "violation_count": len(violations),
        "violations": violations,
        "coverage": {"kept": True},
        **extra,
    }


def test_cap_report_violations_is_identity_without_a_cap():
    violations = [{"rule": "a"}, {"rule": "b"}]
    report = _finished_report(violations, negative_control={"status": "passed"})

    assert cap_report_violations(report, None) is report
    assert cap_report_violations(report, 2) is report
    assert cap_report_violations(report, 5) is report


def test_cap_report_violations_inserts_flags_ahead_of_violations_only():
    """Key positions survive: the two flags land directly before
    ``violations`` (the klayout engine's placement) and a trailing
    ``negative_control`` block stays last. The input report is not mutated."""
    violations = [{"rule": "a"}, {"rule": "b"}, {"rule": "c"}]
    report = _finished_report(violations, negative_control={"status": "passed"})

    capped = cap_report_violations(report, 2)

    assert list(capped) == [
        "violation_count",
        "violations_truncated",
        "violations_serialized",
        "violations",
        "coverage",
        "negative_control",
    ]
    assert capped["violations"] == violations[:2]
    assert capped["violations_truncated"] is True
    assert capped["violations_serialized"] == 2
    assert capped["violation_count"] == 3
    assert list(report) == [
        "violation_count",
        "violations",
        "coverage",
        "negative_control",
    ]
    assert report["violations"] is violations


# ---------------------------------------------------------------------------
# CLI and request document
# ---------------------------------------------------------------------------


def test_cli_curated_max_violations(tmp_path, capsys):
    gds = _hier_gds(tmp_path)
    base = ["drc", gds, "--deck", "sky130", "--format", "json"]

    rc = main([*base, "--max-violations", "1"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert out["violations_truncated"] is True
    assert out["violations_serialized"] == 1
    assert len(out["violations"]) == 1
    assert out["violation_count"] == 3

    rc = main([*base, "--max-violations", "0"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert out["violations"] == []
    assert out["violations_serialized"] == 0
    assert out["violation_count"] == 3

    rc = main([*base, "--max-violations", "-1"])
    assert rc == 1
    err = json.loads(capsys.readouterr().err)
    assert "--max-violations must be >= 0" in err["error"]["message"]


def test_cli_curated_max_violations_clean_run_has_no_cap_fields(tmp_path, capsys):
    """A cap on a clean layout is a clean run: exit 0, no cap fields."""
    path = tmp_path / "clean.gds"
    _make_clean_layout().write(str(path))

    rc = main(
        [
            "drc",
            str(path),
            "--deck",
            "sky130",
            "--max-violations",
            "0",
            "--format",
            "json",
        ]
    )
    out = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert out["status"] == "clean"
    assert "violations_truncated" not in out
    assert "violations_serialized" not in out


def test_cli_engine_both_still_rejects_max_violations(tmp_path, capsys):
    gds = tmp_path / "a.gds"
    gds.write_bytes(b"")

    rc = main(
        [
            "drc",
            str(gds),
            "--engine",
            "both",
            "--deck",
            "sky130",
            "--max-violations",
            "1",
            "--format",
            "json",
        ]
    )

    assert rc == 1
    assert "--max-violations is not supported with --engine both" in (
        capsys.readouterr().err
    )


def test_curated_request_document_max_violations(tmp_path, capsys):
    _hier_gds(tmp_path)
    request = tmp_path / "req.json"
    request.write_text(
        json.dumps({"file": "hier.gds", "deck": "sky130", "max_violations": 1})
    )

    rc = main(["drc", str(request), "--format", "json"])
    out = json.loads(capsys.readouterr().out)

    assert rc == 3
    assert out["violations_truncated"] is True
    assert out["violations_serialized"] == 1
    assert out["violation_count"] == 3


# ---------------------------------------------------------------------------
# schema and --check
# ---------------------------------------------------------------------------


def test_drc_response_schema_validates_capped_curated_report(tmp_path):
    validator = _drc_response_validator()
    gds = _hier_gds(tmp_path)

    validator.validate(run_drc(gds, "sky130", max_violations=1))
    validator.validate(run_drc(gds, "sky130", max_violations=0))


def test_check_drc_report_on_capped_curated_report_passes(tmp_path):
    """``--check`` re-hashes the input and deck only: a capped report is as
    checkable as a full one, which is the point of the cap."""
    gds = _hier_gds(tmp_path)
    report_path = tmp_path / "capped.drc.json"
    _write_report(report_path, run_drc(gds, "sky130", max_violations=1))

    result = check_drc_report(str(report_path))

    assert result["status"] == "match"
    assert all(check["match"] for check in result["checks"])
