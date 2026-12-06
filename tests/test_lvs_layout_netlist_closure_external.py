"""Issue #8547: a hashed ``.include`` recorded ``scope: "external"`` is
``unverifiable`` under ``klt lvs --check``, not ``skipped``.

Split out of ``tests/test_lvs_layout_netlist_closure.py`` (which sits just
under the 500-line per-file ceiling, ``scripts/check_file_size_baseline.py``)
so the CLI-level repros live beside the shared two-level include fixtures they
reuse. The producer / unit-level pin for the same behaviour,
``test_external_scope_include_is_unverifiable``, stays in that module.
"""

from __future__ import annotations

import json
from pathlib import Path

from klayout_tools.cli import main
from test_lvs_layout_netlist_closure import (
    LEAF,
    LEAF_EDITED,
    _check_override,
    _repo,
    _report,
)


def _external_leaf(tmp_path: Path) -> tuple[Path, Path]:
    """Issue #8547's isolating fixture: request, reference, top netlist and mid
    include inside a git repo, **only the leaf outside it** (a sibling of the
    repo directory, reached by an absolute include). The leaf is hashed, but
    recorded ``scope: "external"`` with no path. Returns ``(request, leaf)``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _repo(repo)
    lib = repo / "tech library"
    lib.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    leaf = outside / "leaf.spice"
    leaf.write_text(LEAF)
    (repo / "top.spice").write_text('.include "tech library/mid.spice"\n')
    # Quoted: KLayout cuts an unquoted path at `-` (issue #4605), and the
    # pytest tmp path contains one.
    (lib / "mid.spice").write_text(f'.include "{leaf}"\n')
    (repo / "ref.spice").write_text(LEAF)
    request = repo / "req.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": "top.spice", "top": "top"},
                "reference": {"netlist": "ref.spice", "top": "top"},
            }
        )
    )
    return request, leaf


def _check_plain(report_path: Path, capsys) -> tuple[int, dict]:
    capsys.readouterr()
    rc = main(["lvs", "--check", str(report_path), "--format", "json"])
    return rc, json.loads(capsys.readouterr().out)


def test_check_external_leaf_is_unverifiable_not_match(tmp_path, capsys):
    """The false pass of issue #8547, through the CLI. Every top-level input
    and the mid include verify, so before #8547 the external leaf's
    ``[SKIPPED]`` line left the report ``match`` (exit 0) -- intact or
    edited. Plain ``--check`` now answers ``unverifiable`` (exit 4) either
    way: the recorded hash cannot be re-read, which is not a pass."""
    request, leaf = _external_leaf(tmp_path)
    report, report_path = _report(request)
    assert report["status"] == "match"
    assert [e["scope"] for e in report["environment"]["layout_netlist_closure"]] == [
        "repo",
        "repo",
        "external",
    ]
    capsys.readouterr()

    rc, intact = _check_plain(report_path, capsys)
    assert (rc, intact["status"]) == (4, "unverifiable")
    assert "skipped" not in intact
    (unverifiable,) = [c for c in intact["checks"] if not c["match"]]
    assert unverifiable["field"] == "environment.layout_netlist_closure[2].sha256"
    assert unverifiable["actual"] is None
    assert unverifiable["status"] == "unverifiable"
    assert "'external'" in unverifiable["reason"]

    leaf.write_text(LEAF_EDITED)
    rc, edited = _check_plain(report_path, capsys)
    assert (rc, edited["status"]) == (4, "unverifiable")
    assert "skipped" not in edited
    # Text mode marks the field instead of the old disclosure-only [SKIPPED].
    assert main(["lvs", "--check", str(report_path)]) == 4
    text = capsys.readouterr().out
    assert "  [UNVERIFIABLE] environment.layout_netlist_closure[2].sha256" in text
    assert "[SKIPPED]" not in text

    # --layout re-walks the includes from the selected file, so the leaf is
    # read again: the edit is drift (3), and restoring it is match (0).
    top = request.parent / "top.spice"
    rc, out = _check_override(report_path, top, capsys)
    assert (rc, out["status"]) == (3, "drifted")
    assert [c["field"] for c in out["checks"] if not c["match"]] == [
        "environment.layout_netlist_closure[2].sha256"
    ]
    assert "skipped" not in out
    leaf.write_text(LEAF)
    rc, out = _check_override(report_path, top, capsys)
    assert (rc, out["status"]) == (0, "match")


def test_check_drifted_include_outranks_external_one(tmp_path, capsys):
    """One drifted in-repo include plus one external include: an edit is
    known, so the report is ``drifted`` (exit 3) -- not softened to
    ``unverifiable`` -- and both entries stay visible."""
    request, _ = _external_leaf(tmp_path)
    _, report_path = _report(request)
    mid = request.parent / "tech library" / "mid.spice"
    mid.write_text(mid.read_text() + "* edited\n")

    rc, out = _check_plain(report_path, capsys)
    assert (rc, out["status"]) == (3, "drifted")
    assert "skipped" not in out
    failed = {c["field"]: c for c in out["checks"] if not c["match"]}
    assert list(failed) == [
        "environment.layout_netlist_closure[1].sha256",
        "environment.layout_netlist_closure[2].sha256",
    ]
    assert failed["environment.layout_netlist_closure[1].sha256"]["actual"] is not None
    assert "status" not in failed["environment.layout_netlist_closure[1].sha256"]
    external = failed["environment.layout_netlist_closure[2].sha256"]
    assert external["actual"] is None and external["status"] == "unverifiable"
