"""Issue #9551 on the ``klayout-runset`` engine: the report records the
reference's ``.include`` closure (or why it could not) beside its own
``reference_sha256``, and ``klt lvs --check`` re-hashes it.

Split from ``tests/test_lvs_reference_netlist_closure.py`` (the 500-line
per-file ceiling); rides the fake-klayout rig of
``tests/test_lvs_klayout_runset.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import test_lvs_klayout_runset as base
from klayout_tools import sim_staging
from klayout_tools._digest import sha256_file
from klayout_tools.lvs import check_lvs_report, run_lvs

fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name

CLOSURE = "environment.reference_netlist_closure"


def _seed_repo(tmp_path: Path) -> Path:
    """The runset rig's repo root (what ``lvs_tmp_repo.tmp_path`` seeds), made
    in place so the sibling modules keep pytest's plain ``tmp_path``."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def test_runset_report_records_and_rehashes_the_reference_closure(
    tmp_path, fake_klayout
):
    _seed_repo(tmp_path)
    spice = '.include "leaf.sp"\n' + base.SPICE_ONE
    request = json.loads(base._request(tmp_path, 1, spice=spice))
    leaf = tmp_path / "leaf.sp"
    leaf.write_text("* leaf.sp: an include with no devices\n")
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"

    env = report["environment"]
    assert "reference_netlist_closure_error" not in env
    assert env["reference_netlist_closure"] == [
        {"path": "ref.sp", "scope": "repo", "sha256": env["reference_sha256"]},
        {"path": "leaf.sp", "scope": "repo", "sha256": sha256_file(str(leaf))},
    ]
    # No layout closure for a GDS layout: unchanged, as for the klayout engine.
    assert "layout_netlist_closure" not in env

    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    result = check_lvs_report(str(report_path))
    assert result["status"] == "match"
    assert [c["field"] for c in result["checks"]] == [
        "environment.layout_sha256",
        "environment.reference_sha256",
        "provenance.runset.content_hash",
        f"{CLOSURE}[1].sha256",
    ]
    leaf.write_text("* leaf.sp: edited\n")
    result = check_lvs_report(str(report_path))
    assert result["status"] == "drifted"
    (moved,) = [c for c in result["checks"] if not c["match"]]
    assert (moved["field"], moved["file"]) == (f"{CLOSURE}[1].sha256", "leaf.sp")


def test_runset_reports_the_recording_error_instead(
    tmp_path, fake_klayout, monkeypatch
):
    _seed_repo(tmp_path)
    monkeypatch.setattr(sim_staging, "MAX_STAGED_INCLUDES", 1)
    spice = '.include "mid.sp"\n' + base.SPICE_ONE
    request = json.loads(base._request(tmp_path, 1, spice=spice))
    (tmp_path / "mid.sp").write_text(".inc leaf.sp\n")
    (tmp_path / "leaf.sp").write_text("* leaf.sp: an include with no devices\n")
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"

    env = report["environment"]
    assert "reference_netlist_closure" not in env
    assert (
        "it exceeds the shared include resolver's limit of 1 files"
        in env["reference_netlist_closure_error"]
    )
