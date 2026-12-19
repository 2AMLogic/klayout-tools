"""An ``lvs`` citation of T1 item 4 is refused when its layout drifted (#9705).

``klt lvs`` records the layout netlist it compared (``layout.path`` plus the
``provenance.input.content_hash`` / ``environment.layout_sha256`` digests), and
``klt signoff`` re-hashes that file into ``citation.input_verified``. Before
this change a layout that no longer matched (``input_verified: false``) was
published inside the very citation the grader approved: item 4 stayed ``met``
for a compare of a *different* layout against the reference.

The cases use the checked-in ``examples/signoff`` report, copied into a real
git checkout and graded from a different working directory -- the harness the
reference-side sibling (#9684) uses -- so the layout is placed by the cited
report's own location, not by where the grader happens to run.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from test_signoff_input_index_basis import _git, _git_checkout

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "signoff"
REPORT = "examples/signoff/lvs.json"
LAYOUT = "examples/signoff/layout.spice"
#: A second report over its own copy of the layout, for the mixed-list case.
OTHER_REPORT = "examples/signoff/lvs_other.json"
OTHER_LAYOUT = "examples/signoff/layout_other.spice"


def _checkout(tmp_path: Path) -> Path:
    """A git checkout committing the example report and both netlists, plus a
    second report whose layout is a byte-identical copy under another name."""
    repo = _git_checkout(tmp_path, "evidence", gitignore="")
    target = repo / "examples" / "signoff"
    target.mkdir(parents=True)
    for name in ("lvs.json", "layout.spice", "schematic.spice"):
        shutil.copy(EXAMPLES / name, target / name)
    shutil.copy(EXAMPLES / "layout.spice", repo / OTHER_LAYOUT)
    other = json.loads((EXAMPLES / "lvs.json").read_text())
    other["layout"]["path"] = OTHER_LAYOUT
    (repo / OTHER_REPORT).write_text(json.dumps(other))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "evidence")
    return repo


def _grade(repo: Path, evidence, monkeypatch, tmp_path: Path) -> dict:
    """Item 4 as graded from outside the checkout (absolute citation paths)."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(exist_ok=True)
    monkeypatch.chdir(elsewhere)
    if isinstance(evidence, list):
        cited = [str(repo / path) for path in evidence]
    else:
        cited = str(repo / evidence)
    report = build_tier_report(
        {"block": "demo", "kind": "analog", "evidence": {"4": cited}}
    )
    return next(item for item in report["items"] if item["id"] == 4)


def _edit(repo: Path, path: str) -> None:
    """Change the named netlist after the compare."""
    with (repo / path).open("a") as handle:
        handle.write("* edited after the compare ran\n")


def test_current_layout_stays_met_and_verified(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    item = _grade(repo, REPORT, monkeypatch, tmp_path)
    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["input_verified"] is True


def test_layout_edited_after_the_compare_is_stale_evidence(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    _edit(repo, LAYOUT)
    item = _grade(repo, REPORT, monkeypatch, tmp_path)
    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None


def test_reference_diagnostics_survive_when_both_netlists_drift(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    reference = "examples/signoff/schematic.spice"
    _edit(repo, LAYOUT)
    _edit(repo, reference)
    item = _grade(repo, REPORT, monkeypatch, tmp_path)
    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["detail"]["reference_drift"]["state"] == "stale"
    assert item["detail"]["reference_drift"]["reference"] == reference


def test_unverifiable_layout_keeps_its_grade_missing(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    (repo / LAYOUT).unlink()
    item = _grade(repo, REPORT, monkeypatch, tmp_path)
    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["input_verified"] is None


def test_unverifiable_layout_keeps_its_grade_untracked(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    _git(repo, "rm", "-q", "--cached", LAYOUT)
    _edit(repo, LAYOUT)
    item = _grade(repo, REPORT, monkeypatch, tmp_path)
    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["input_verified"] is None


def test_one_stale_member_of_a_list_names_the_stale_report(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    _edit(repo, OTHER_LAYOUT)
    item = _grade(repo, [REPORT, OTHER_REPORT], monkeypatch, tmp_path)
    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["detail"]["failed_citations"] == [str(repo / OTHER_REPORT)]
    graded = {
        entry["citation"]: (entry["status"], entry["reason"])
        for entry in item["citations_graded"]
    }
    assert graded == {
        str(repo / REPORT): ("met", None),
        str(repo / OTHER_REPORT): ("unmet", "stale_evidence"),
    }


@pytest.mark.parametrize("drifted", [False, True])
def test_json_contract_from_outside_the_checkout(
    tmp_path, monkeypatch, capsys, drifted
):
    repo = _checkout(tmp_path)
    if drifted:
        _edit(repo, LAYOUT)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "block": "demo",
                "kind": "analog",
                "evidence": {"4": str(repo / REPORT)},
            }
        )
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    main(["signoff", "--manifest", str(manifest), "--format", "json"])
    item = next(
        item for item in json.loads(capsys.readouterr().out)["items"] if item["id"] == 4
    )
    expected = ("unmet", "stale_evidence") if drifted else ("met", None)
    assert (item["status"], item["reason"]) == expected
