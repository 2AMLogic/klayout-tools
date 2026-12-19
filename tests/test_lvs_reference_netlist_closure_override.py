"""Issue #9551: ``klt lvs --check --reference <path>`` re-walks the
reference's recorded ``.include`` closure from the selected file, and a
reference outside the report's repository is ``unverifiable`` until it does.

Split from ``tests/test_lvs_reference_netlist_closure.py`` (the 500-line
per-file ceiling, ``scripts/check_file_size_baseline.py``); reuses its
fixtures.
"""

from __future__ import annotations

import json
from pathlib import Path

from klayout_tools.cli import main
from test_lvs_layout_netlist_closure import _repo, _report
from test_lvs_reference_netlist_closure import (
    CLOSURE,
    LEAF,
    LEAF_EDITED,
    TOP,
    _check_plain,
    _request,
    _write_tree,
)


def _check_override(report_path: Path, reference: Path, capsys) -> tuple[int, dict]:
    capsys.readouterr()
    rc = main(
        [
            "lvs",
            "--check",
            str(report_path),
            "--reference",
            str(reference),
            "--format",
            "json",
        ]
    )
    return rc, json.loads(capsys.readouterr().out)


def _two_trees(tmp_path: Path) -> tuple[dict[str, Path], Path]:
    """Identical references ``A/top.spice`` and ``B/top.spice``, each with its
    own ``tech library/mid.spice`` -> ``leaf.spice``, beside a flat layout.
    The report is produced from A. Returns ``(leaves, report_path)``."""
    root = _repo(tmp_path)
    (root / "layout.spice").write_text(LEAF + TOP)
    leaves = {name: _write_tree(root / name) for name in ("A", "B")}
    request = _request(
        root,
        {"netlist": "layout.spice", "top": "top"},
        {"netlist": "A/top.spice"},
    )
    _, report_path = _report(request)
    return leaves, report_path


def test_override_b_edited_a_intact_drifts(tmp_path, capsys):
    leaves, report = _two_trees(tmp_path)
    leaves["B"].write_text(LEAF_EDITED)
    rc, out = _check_override(report, tmp_path / "B" / "top.spice", capsys)
    assert (rc, out["status"]) == (3, "drifted")
    assert [(c["field"], c["file"]) for c in out["checks"] if not c["match"]] == [
        (f"{CLOSURE}[2].sha256", "B/tech library/leaf.spice")
    ]


def test_override_b_intact_a_edited_matches(tmp_path, capsys):
    leaves, report = _two_trees(tmp_path)
    leaves["A"].write_text(LEAF_EDITED)
    rc, out = _check_override(report, tmp_path / "B" / "top.spice", capsys)
    assert (rc, out["status"]) == (0, "match")


def test_override_missing_b_leaf_is_unverifiable(tmp_path, capsys):
    leaves, report = _two_trees(tmp_path)
    leaves["B"].unlink()
    rc, out = _check_override(report, tmp_path / "B" / "top.spice", capsys)
    assert (rc, out["status"]) == (4, "unverifiable")


def test_reference_outside_the_repo_is_unverifiable_until_overridden(tmp_path, capsys):
    """One repo root per report (#5631): a reference beside the layout's
    checkout reads ``scope: "external"``. Its closure is hashed, so plain
    ``--check`` cannot file it under ``skipped`` -- it is ``unverifiable``
    (#8547) -- and ``--reference`` re-walks it from the named file."""
    leaf = _write_tree(tmp_path / "outside")
    repo = _repo(tmp_path / "repo")
    (repo / "layout.spice").write_text(LEAF + TOP)
    request = _request(
        repo,
        {"netlist": "layout.spice", "top": "top"},
        {"netlist": str(tmp_path / "outside" / "top.spice")},
    )
    report, report_path = _report(request)
    assert report["reference"] == {"path": None, "scope": "external"}
    closure = report["environment"]["reference_netlist_closure"]
    assert [e["scope"] for e in closure] == ["external"] * 3
    assert all(e["path"] is None and len(e["sha256"]) == 64 for e in closure)

    rc, plain = _check_plain(report_path, capsys)
    assert (rc, plain["status"]) == (4, "unverifiable")
    assert "skipped" not in plain
    rc, overridden = _check_override(
        report_path, tmp_path / "outside" / "top.spice", capsys
    )
    assert (rc, overridden["status"]) == (0, "match")
    leaf.write_text(LEAF_EDITED)
    rc, overridden = _check_override(
        report_path, tmp_path / "outside" / "top.spice", capsys
    )
    assert (rc, overridden["status"]) == (3, "drifted")
